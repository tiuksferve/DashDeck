// DashDeck Web: som. Os quadros binários "A" do dashd (PCM de 16 bits, mono, 16 kHz, little-endian; os mesmos que
// o cubo toca na coluna) vão para uma fila no Web Audio. "stream" diz o tamanho da fila (ms); o Rádio manda os
// quadros sem ela. Os navegadores só deixam tocar depois de um toque na página: o primeiro toque destrava o som.
'use strict';

const Snd = {
  RATE: 16000,
  ctx: null, gain: null,
  target: 0.3,          // fila alvo (s)
  next: 0,              // quando começa o próximo quadro (tempo do AudioContext)
  last: 0,              // último quadro recebido (performance.now)
  muted: localStorage.getItem('dd_mute') === '1',
  vol: 1,               // volume do Rádio (0..1)
  bytes: 0,             // bytes recebidos (dados técnicos do Rádio)
  blocked: false,       // chegou som antes de um toque: o botão pisca

  unlock() {
    if (!this.ctx) {
      // taxa nativa do aparelho: o iOS dá silêncio ou ruído com um AudioContext a 16 kHz; os buffers de 16 kHz
      // são reamostrados pelo próprio Web Audio
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      this.gain = this.ctx.createGain();
      this.gain.gain.value = this.muted ? 0 : this.vol;
      this.gain.connect(this.ctx.destination);
      // iOS 17+: tocar mesmo com o interruptor de silêncio ligado (como um leitor de música)
      try { if (navigator.audioSession) navigator.audioSession.type = 'playback'; } catch { /* sem suporte */ }
    }
    // o iOS só destrava de vez se algo tocar dentro do gesto: um instante de silêncio
    try {
      const src = this.ctx.createBufferSource();
      src.buffer = this.ctx.createBuffer(1, 1, 22050);
      src.connect(this.ctx.destination);
      src.start(0);
    } catch { /* nada */ }
    // "suspended" (antes do toque) ou "interrupted" (iOS: chamada, ecrã bloqueado)
    if (this.ctx.state !== 'running') this.ctx.resume().then(() => { this.blocked = false; this.ui(); }).catch(() => {});
    return this.ctx;
  },

  stream(on, ms) {
    this.target = Math.max(0.1, Math.min(0.8, (ms || 300) / 1000));
    this.next = 0;
    if (!on) this.last = 0;
    this.ui();
  },

  pcm(buf) {   // ArrayBuffer com o 'A' no byte 0
    this.bytes += buf.byteLength - 1;
    const fresh = !this.last || performance.now() - this.last > 1500;
    this.last = performance.now();
    if (fresh) this.ui();
    const ctx = this.ctx;
    if (!ctx || ctx.state !== 'running') {
      if (!this.blocked) { this.blocked = true; this.ui(); }
      return;
    }
    const n = (buf.byteLength - 1) >> 1;
    if (n <= 0) return;
    const now = ctx.currentTime;
    if (this.next < now + 0.02) this.next = now + this.target;    // fila vazia (arranque ou Wi-Fi lento): volta a encher
    else if (this.next > now + this.target + 0.5) return;         // atrasado demais: deita fora até a fila baixar
    const ab = ctx.createBuffer(1, n, this.RATE);
    const ch = ab.getChannelData(0), dv = new DataView(buf, 1, n * 2);
    for (let i = 0; i < n; i++) ch[i] = dv.getInt16(i * 2, true) / 32768;
    const src = ctx.createBufferSource();
    src.buffer = ab;
    src.connect(this.gain);
    src.start(this.next);
    this.next += n / this.RATE;
  },

  // Sequência de bips do cubo ({"t":"tones","seq":[[Hz, ms], ...]}, 0 Hz = pausa)
  tones(seq) {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== 'running' || this.muted || !Array.isArray(seq)) return;
    let t = ctx.currentTime + 0.02;
    for (const [hz, ms] of seq) {
      const d = Math.max(0, ms) / 1000;
      if (hz > 0) {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.type = 'square';
        o.frequency.value = hz;
        g.gain.setValueAtTime(0.08, t);
        g.gain.setValueAtTime(0, t + d);
        o.connect(g).connect(ctx.destination);
        o.start(t);
        o.stop(t + d + 0.01);
      }
      t += d;
    }
  },

  toggle() {
    this.unlock();
    if (this.blocked) return;   // o toque destravou: não silencia já
    this.muted = !this.muted;
    localStorage.setItem('dd_mute', this.muted ? '1' : '0');
    if (this.gain) this.gain.gain.value = this.muted ? 0 : this.vol;
    this.ui();
  },

  volume(v) {
    this.vol = Math.max(0, Math.min(1, v));
    if (this.gain) this.gain.gain.value = this.muted ? 0 : this.vol;
  },

  queueMs() { return this.ctx && this.next ? Math.max(0, Math.round((this.next - this.ctx.currentTime) * 1000)) : 0; },
  takeBytes() { const b = this.bytes; this.bytes = 0; return b; },

  playing() { return this.last && performance.now() - this.last < 1500; },

  ui() {
    const b = document.getElementById('snd');
    if (!b) return;
    b.hidden = !this.playing();
    b.textContent = this.muted ? '🔇' : '🔊';
    b.classList.toggle('blink', this.blocked);
    b.title = this.blocked ? 'Toque para ouvir' : this.muted ? 'Ligar o som' : 'Silenciar';
  },
};

// o primeiro toque em qualquer sítio destrava o som (ex.: o toque em "Ouvir"). Nos ecrãs tácteis o pointerdown
// não conta como gesto para o áudio (Chrome Android, Safari iOS): só o fim do toque (pointerup/touchend/click).
for (const ev of ['pointerup', 'touchend', 'click', 'keydown', 'mousedown']) {
  document.addEventListener(ev, () => { if (!Snd.ctx || Snd.ctx.state !== 'running') Snd.unlock(); }, { capture: true });
}
// ao voltar ao separador (iOS suspende o áudio em segundo plano) tenta retomar; se não der, o 🔊 pisca
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && Snd.ctx && Snd.ctx.state !== 'running') Snd.ctx.resume().catch(() => {});
});
setInterval(() => Snd.ui(), 1000);
