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
  st: { total: 0, played: 0, blockedN: 0, late: 0, err: '', stuck: 0 },   // contagens para o diagnóstico
  stuck: false,         // o AudioContext diz "running" mas o relógio não anda (Safari do iPhone): recriar num toque
  ctT: 0, ctWall: 0,    // último currentTime visto e quando (performance.now)
  unlockedAt: 0,        // último toque que destravou (performance.now)
  silentEl: null,       // <audio> com um instante de silêncio: ativa a sessão de áudio do iOS

  unlock() {
    if (!this.ctx || this.ctx.state !== 'running' || this.stuck) this.unlockedAt = performance.now();
    if (this.ctx && this.stuck) {   // relógio parado: só um AudioContext novo, criado dentro do toque, volta a tocar
      try { this.ctx.close(); } catch { /* já fechado */ }
      this.ctx = this.gain = null;
      this.stuck = false;
      this.next = 0;
    }
    if (!this.ctx) {
      // iOS 17+: tocar mesmo com o interruptor de silêncio ligado. Tem de ser ANTES de criar o AudioContext:
      // mudado depois, o Safari deixa-o "running" mas parado (sem som e com o relógio a zero)
      try { if (navigator.audioSession && navigator.audioSession.type !== 'playback') navigator.audioSession.type = 'playback'; } catch { /* sem suporte */ }
      // taxa nativa do aparelho: o iOS dá silêncio ou ruído com um AudioContext a 16 kHz; os buffers de 16 kHz
      // são reamostrados pelo próprio Web Audio
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      this.gain = this.ctx.createGain();
      this.gain.gain.value = this.muted ? 0 : this.vol;
      this.gain.connect(this.ctx.destination);
      this.ctT = -1; this.ctWall = 0;
    }
    // iOS: um <audio> a tocar dentro do toque ativa a sessão de áudio da página (também para o Web Audio)
    try {
      if (!this.silentEl) {
        const n = 800, b = new ArrayBuffer(44 + n * 2), v = new DataView(b);   // WAV de 0,1 s de silêncio (8 kHz)
        const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
        w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVEfmt '); v.setUint32(16, 16, true);
        v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, 8000, true); v.setUint32(28, 16000, true);
        v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, n * 2, true);
        this.silentEl = new Audio(URL.createObjectURL(new Blob([b], { type: 'audio/wav' })));
        this.silentEl.setAttribute('playsinline', '');
      }
      this.silentEl.play().catch(() => {});
    } catch { /* sem <audio> */ }
    // o iOS só destrava de vez se algo tocar dentro do gesto: um instante de silêncio
    try {
      const src = this.ctx.createBufferSource();
      src.buffer = this.ctx.createBuffer(1, 1, 22050);
      src.connect(this.ctx.destination);
      src.start(0);
    } catch { /* nada */ }
    // "suspended" (antes do toque) ou "interrupted" (iOS: chamada, ecrã bloqueado)
    if (this.ctx.state !== 'running') this.ctx.resume().then(() => { this.blocked = false; this.ui(); }).catch(() => {});
    else if (this.blocked) { this.blocked = false; this.ui(); }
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
    this.st.total += buf.byteLength - 1;
    const fresh = !this.last || performance.now() - this.last > 1500;
    this.last = performance.now();
    if (fresh) this.ui();
    const ctx = this.ctx;
    if (ctx && ctx.state === 'running' && !this.stuck) {   // o relógio anda? (no iPhone pode ficar parado)
      const t = performance.now();
      if (ctx.currentTime !== this.ctT) { this.ctT = ctx.currentTime; this.ctWall = t; }
      else if (this.ctWall && t - this.ctWall > 1500) {
        this.stuck = true;
        this.st.stuck++;
        ctx.resume().catch(() => {});   // sem toque pode não chegar: o 🔊 pisca a pedir um
      } else if (!this.ctWall) this.ctWall = t;
    }
    if (!ctx || ctx.state !== 'running' || this.stuck) {
      this.st.blockedN++;
      if (!this.blocked) { this.blocked = true; this.ui(); }
      return;
    }
    const n = (buf.byteLength - 1) >> 1;
    if (n <= 0) return;
    const now = ctx.currentTime;
    if (this.next < now + 0.02) this.next = now + this.target;    // fila vazia (arranque ou Wi-Fi lento): volta a encher
    else if (this.next > now + this.target + 0.5) { this.st.late++; return; }   // atrasado demais: deita fora até a fila baixar
    try {
      const ab = ctx.createBuffer(1, n, this.RATE);
      const ch = ab.getChannelData(0), dv = new DataView(buf, 1, n * 2);
      for (let i = 0; i < n; i++) ch[i] = dv.getInt16(i * 2, true) / 32768;
      const src = ctx.createBufferSource();
      src.buffer = ab;
      src.connect(this.gain);
      src.start(this.next);
      this.next += n / this.RATE;
      this.st.played++;
      if (this.blocked) { this.blocked = false; this.ui(); }
    } catch (e) {
      this.st.err = String(e).slice(0, 80);   // ex.: navegador que não aceita buffers de 16 kHz
    }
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
    // o toque que destravou o som (o pointerup chega antes do click) não silencia
    if (performance.now() - (this.unlockedAt || 0) < 1500) return;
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
  document.addEventListener(ev, () => { if (!Snd.ctx || Snd.ctx.state !== 'running' || Snd.stuck) Snd.unlock(); }, { capture: true });
}
// ao voltar ao separador (iOS suspende o áudio em segundo plano) tenta retomar; se não der, o 🔊 pisca
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && Snd.ctx && Snd.ctx.state !== 'running') Snd.ctx.resume().catch(() => {});
});
setInterval(() => Snd.ui(), 1000);

// diagnóstico: com som a chegar, o estado do áudio vai para o registo do dashd (3 s depois de começar e a cada 20 s)
(() => {
  let since = 0, last = 0, got = 0;
  setInterval(() => {
    if (!Snd.playing()) { since = 0; return; }
    const now = performance.now();
    if (!since) { since = now; got = Snd.st.total; return; }
    if (now - since < 3000 || now - last < 20000) return;
    last = now;
    const c = Snd.ctx;
    send({ t: 'diag', ctx: c ? c.state : 'none', sr: c ? c.sampleRate : 0, q: Snd.queueMs(), blocked: Snd.blocked,
           muted: Snd.muted, vol: Snd.vol, kbs: Math.round((Snd.st.total - got) / ((now - since) / 1000) / 100) / 10,
           played: Snd.st.played, blockedN: Snd.st.blockedN, late: Snd.st.late, err: Snd.st.err, stuck: Snd.st.stuck,
           ct: c ? Math.round(c.currentTime * 10) / 10 : null, session: navigator.audioSession ? navigator.audioSession.type : null,
           gain: Snd.gain ? Snd.gain.gain.value : null,
           hidden: document.hidden, ua: navigator.userAgent.slice(0, 120) });
  }, 1000);
})();
